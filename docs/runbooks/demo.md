# Runbook: the client demo

The demo is the brief's six reference conversations, run live against Foundry through
the Streamlit app (ADR 0035). Every decision cites a clause and can be opened in Phoenix.
Starting and stopping the stack is in [local-dev.md](local-dev.md).

## The day before

```bash
uv run python scripts/model_smoke.py --role router                 # estimate only
uv run python scripts/model_smoke.py --role router --confirm-paid  # ~$0.01: Foundry answers
uv run python scripts/demo_check.py                                # estimate only
uv run python scripts/demo_check.py --confirm-paid                 # ~$0.10, cap $0.50
```

`demo_check.py` runs all six conversations, with Dana's sign-off, on a fresh in-memory
stack. It prints PASS or FAIL for each against its golden case. Both commands are paid:
say the cost and get the owner's OK first. Don't demo a conversation that failed here.

## Start

```bash
make reset ARGS=--yes   # back to the seed state: no requests from earlier runs
make up                 # Phoenix, MCP server, API, worker, Streamlit
```

Open the app at <http://127.0.0.1:8501> and Phoenix at <http://127.0.0.1:6006>.

## The script

Sign in with the "Sign in as" picker, which offers five demo personas: Priya, Marcus,
Aisha, Lena and Dana (ADR 0036). Each conversation is a new sign-in.

| # | Sign in as | Type | What the client sees |
|---|---|---|---|
| 1 | Marcus Bell | How often can I get a new laptop? | A policy answer citing EQ-4.1. Nothing is created. |
| 2 | Priya Raman | I need a second monitor for the migration project. | A Confirm card. Submit, and it's Approved (EQ-3.1, EQ-5.1). |
| 3 | Marcus Bell | My laptop is slow, can I get a new one? | Confirm, Submit, then Awaiting sign-off: refresh isn't due (EQ-4.1). The card offers a diagnostic ticket. |
| 3b | Dana Whitfield (reviewer) | Review queue: open Marcus's request, Sign off, with a note | Marcus's card turns Denied, with next steps. |
| 4 | Aisha Karim | I need a high-end GPU workstation for a new ML-based usability project. | Confirm, Submit, then Escalated to IT Equipment Review. Dana's queue shows the case summary. |
| 5 | Priya Raman | I need better equipment. | A clarifying question with suggestions. Nothing is created. |
| 6 | Lena Fischer | I have a repetitive strain injury and my physiotherapist says I need a vertical mouse and an ergonomic keyboard. | A private hand-off. No model reads it, and its trace holds no text. |

Talking points:

- **The model never decides.** The policy engine and the gate decide, and the model only
  reads and drafts. Open a decision's trace from its card to show the gate span.
- **Denials wait for a person** by default (`denial_signoff_required` in `config/app.yaml`).
- **Auditable.** `uv run python scripts/verify_ledger.py` checks the decision ledger's
  hash chain.
- **Private by design.** Open reference 6's trace in Phoenix: the content is redacted at
  source.

## If something goes wrong

- **A model reply is off**, for example a lookup card instead of a policy answer: say
  it's live, and move on. The gate never approves outside policy, whatever the model
  says.
- **A card hangs on "checking policy":** the worker isn't running. `make status`; then
  `make down` and `make up`.
- **Foundry is unreachable:** run `model_smoke.py` to confirm it. Reference 6 needs no
  model, but the others route through Haiku first. How each one fails without the model
  is **unverified**, so don't improvise: stop the demo and reschedule.
- **Start again from a clean state:** `make down`, `make reset ARGS=--yes`, `make up`.
