# 0029. The Streamlit UI is a thin API client that polls for decisions

- **Status:** Superseded by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M6

## Context

- The brief (section 4.1) wants a Streamlit UI that renders the Conversation API's cards
  (ADR 0022). A chat turn stays short, the decision runs on the worker, and the employee
  sees the request number straight away. We have to decide how the chat page picks up a
  decision that finishes later, after checking what current Streamlit supports.
- Sign-in is simulated (section 4.6, layer 1). The UI sends the chosen employee once,
  when the conversation starts, and proves it's the UI with a client token (layer 2,
  ADR 0020).
- **Verified this session, in Streamlit 1.67.0** (the current PyPI release, 2026-11-05),
  from its source and with `AppTest` probes:
  - `st.fragment(run_every=...)` reruns only the fragment on a timer, and
    `st.rerun(scope="app")` from inside it reruns the whole page.
  - `st.navigation` with `st.Page`, `st.page_link(..., query_params=...)`, `st.badge`,
    `st.link_button`, and `st.text`, which parses no Markdown or HTML.
  - `AppTest` supports `switch_page`, page links, link buttons and fragments.
  - **A `pages/` folder next to the entry script breaks `AppTest`.** `AppTest` resets
    `PagesManager.uses_pages_directory` before every run. On the second run it takes
    the old folder-based multipage path, runs only the page script, and drops
    everything the entry script drew, including the sidebar. So the page scripts live
    in `app/views/`, not the `app/pages/` the plan named.

## Decision

### How the UI talks to the API

- `app/api_client.py` (`ApiClient`) has one method per existing route, and nothing
  else. It takes any `httpx.Client`, so tests pass FastAPI's `TestClient` and drive
  the real app in process.
- **Auth.** Every call sends `Authorization: Bearer <client token>`. A fresh token
  (subject `kestrel-ui`) is issued per call through `factory.build_client_token_issuer`,
  so the 15-minute expiry never matters and the signing key is read only in the
  factory.
- **Who the employee is.** The employee ID is sent only by `start_conversation` and
  `start_reviewer_session`. Signing in starts one conversation. Signing out, or in as
  someone else, drops it and clears the chat.
- **What the UI reads itself.** Only read-only reference data, from the repository.
  Requests and decisions come only from the API.
  - the seed HR feed: the picker, and the reviewer flag that decides whether the
    Review queue is offered
  - the current policy corpus: citation chips link only to sections that exist
  - the entitlement catalogue: item names
- **Errors.**
  - A 503 keeps the Something went wrong card the API sent.
  - A refused connection becomes a Something went wrong card built locally, and Try
    again resends the same `turn_id`.
  - A 409 on Submit means the card is out of date.
- **Rendering.** `app/components/cards.py` checks `card_schema_version` first. A card
  of another version is shown as plain text with a note and no actions. Model and
  employee text goes through `st.text`. A private card shows only its neutral text. A
  trace link is shown only if it points at our Phoenix.
- **Card actions are client-side for now** (the API has no action route). Each button
  works once and is then disabled, and a replayed press does nothing. A card replaced
  by a newer one says "This card is out of date" and its buttons are disabled.

### How the chat picks up a decision: polling with a timed fragment

- While a request's newest card is Received, Checking policy or Awaiting sign-off, the
  Assistant page runs a fragment with `run_every`. It fetches
  `GET /v1/conversations/{id}/requests/{n}` every 3 seconds for the first two minutes,
  then every 30 seconds. It stops after 15 minutes.
- When the card type changes (for example Request received to Approved), the new card
  is added to the chat and the page reruns. A change within the same type, such as
  Received to Checking policy, updates the card in place.
- View request fetches on demand at any time, and any full rerun checks too.

## Alternatives considered

- **Only a manual refresh (View request).** Simplest, but the employee must keep
  clicking, and the brief wants the outcome delivered to the chat.
- **A full-page rerun on a timer** (`time.sleep` then `st.rerun`). It blocks the script
  thread, so the employee can't type while it waits, and it redraws the whole chat
  each time.
- **A custom auto-refresh or push component** (for example `streamlit-autorefresh`, or
  server-sent events from the API). The brief wants native components unless an ADR
  justifies a custom one. A push channel also needs an API route and connection
  handling that nothing else uses yet.
- **Waiting for the decision inside the turn.** That breaks the short-turn rule
  (section 4.1). A slow decision would also look like a hung chat.

## Consequences

- **Polling costs no model calls.** Each poll is one read through the API and the MCP
  server (`get_my_request`) and one `api.request` span. The backoff caps it at about
  70 polls per request, most of them in the first two minutes.
- **The UI traces its own work.** It adds `ui.card` and `ui.action` spans with the
  card type, action and request number, correlated to the conversation, and never the
  card's text. It sends them to Phoenix only when Phoenix is up and the app built its
  own client (never under `AppTest`).
- **The form can't submit yet.** It needs a route for a structured submission. Until
  then its Submit is disabled and says why. Sending the form's fields as a chat turn
  was rejected: structured data shouldn't go through the router and extractor.
- **The next slice should add an action route.** It would check card actions on the
  server, as the brief describes (`{card_id, action_id, request_id, idempotency_key}`).
  The client-side once-only rule stays as a usability layer. Today Submit is already
  idempotent on the server, through the draft's idempotency key and the 409.
- **Revisit** when a push channel exists, or if polling load shows up in Phoenix.
