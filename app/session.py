"""Who is signed in, the API client, and the read-only reference data the pages show.

Sign-in is simulated (brief section 4.6, layer 1): the "sign in as" picker offers the
five demo personas (ADR 0036), and signing in starts one conversation, bound by the API
to that employee. That is the only time the UI sends an employee ID. Signing out or in
as someone else drops the conversation and the chat.

Reference data comes from the repository, read-only: the seed dataset (the picker and
the reviewer flag), the policy corpus (citation chips link only to sections that exist)
and the entitlement catalogue (item names, the form's picker). Decisions and requests
come only from the API.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import streamlit as st

from app.api_client import ApiClient, ApiError, ApiUnavailableError, default_client
from kestrel.config import Settings
from kestrel.data.dataset import load_dataset
from kestrel.data.entitlements import load_entitlements
from kestrel.domain.entitlements import Entitlements
from kestrel.domain.models import Employee
from kestrel.errors import ConfigurationError
from kestrel.factory import build_clock
from kestrel.retrieval.corpus import load_documents, quarantine_superseded

ROOT = Path(__file__).resolve().parents[1]
API_KEY = "kestrel.api"
EMPLOYEE_KEY = "kestrel.employee_id"
CONVERSATION_KEY = "kestrel.conversation_id"
CHAT_KEY = "kestrel.chat"
POLICY_PAGE = "views/policy.py"
SIGN_IN_FIRST = "Choose who you are under **Sign in as** in the sidebar, then sign in."
# The demo personas the picker offers (ADR 0036), in this order: one per kind of request
# in the demo script, plus Dana, who reviews. The rest of the seed stays for the tests.
PERSONAS = ("KES-1001", "KES-1002", "KES-1003", "KES-1006", "KES-1004")


# --- reference data (cached per process; the files change only with a commit) -------------


@st.cache_resource
def settings() -> Settings:
    """The app's settings (only paths, the clock and the Phoenix URL are used)."""
    return Settings.from_env(os.environ, ROOT)


@st.cache_resource
def employees() -> Mapping[str, Employee]:
    """The seeded HR feed, by employee ID, for the picker."""
    dataset = load_dataset(settings().seed_dir)
    return {e.employee_id: e for e in dataset.employees}


def personas() -> Mapping[str, Employee]:
    """The demo personas the picker offers, in :data:`PERSONAS` order."""
    people = employees()
    return {i: people[i] for i in PERSONAS}


@st.cache_resource
def policy_sections() -> Mapping[str, str]:
    """Section ID to title, for every coded section of the current policy versions."""
    kept, _ = quarantine_superseded(load_documents(settings().policy_dir))
    return {s.code: s.title for doc in kept for s in doc.sections if s.code}


@st.cache_resource
def entitlements() -> Entitlements:
    """The structured entitlement data (item names and role bundles)."""
    return load_entitlements(settings().policy_dir / "entitlements.yaml")


def item_names() -> Mapping[str, str]:
    """Catalogue item names by ID."""
    return {item_id: item.name for item_id, item in entitlements().catalogue.items()}


def role_items(employee: Employee) -> list[tuple[str, str]]:
    """The catalogue items the employee's role bundle includes, as (ID, name)."""
    data = entitlements()
    bundle = data.bundles.get(employee.bundle_id or "")
    if bundle is None:
        return []
    return [(i, item.name) for i, item in data.catalogue.items() if bundle.includes(i)]


def today() -> date:
    """Today on the app's clock (``KESTREL_AS_OF`` pins it for the demo, ADR 0013)."""
    return build_clock(settings()).now().date()


def is_reviewer(employee: Employee) -> bool:
    """May open the Review queue: flagged as a reviewer and active today."""
    return employee.is_reviewer and employee.is_active_on(today())


# --- the API and the signed-in employee ---------------------------------------------------


def api() -> ApiClient:
    """The session's API client; built from ``.env`` unless one was put here (tests)."""
    client = st.session_state.get(API_KEY)
    if not isinstance(client, ApiClient):
        _tracing()
        client = default_client()
        st.session_state[API_KEY] = client
    return client


@st.cache_resource
def _tracing() -> bool:
    """Send the UI's spans to Phoenix when it's up (as the MCP server does, ADR 0003)."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider

    from kestrel.telemetry.setup import build_tracer_provider, phoenix_is_reachable

    config = settings()
    if isinstance(trace.get_tracer_provider(), TracerProvider):
        return True
    if not phoenix_is_reachable(config.phoenix_url):
        return False
    trace.set_tracer_provider(
        build_tracer_provider(
            project_name=f"kestrel-{config.env}",
            environment=config.env,
            endpoint=f"{config.phoenix_url}/v1/traces",
        )
    )
    return True


def signed_in() -> Employee | None:
    """The employee this session signed in as, if any."""
    employee_id = st.session_state.get(EMPLOYEE_KEY)
    return employees().get(employee_id) if isinstance(employee_id, str) else None


def conversation_id() -> str | None:
    """The conversation the API bound to the signed-in employee."""
    value = st.session_state.get(CONVERSATION_KEY)
    return value if isinstance(value, str) else None


def chat() -> list[dict[str, Any]]:
    """The chat history: employee turns and the cards the API returned."""
    history = st.session_state.setdefault(CHAT_KEY, [])
    assert isinstance(history, list)
    return history


def sign_in(employee_id: str) -> str | None:
    """Start a conversation bound to this employee. Return an error to show, or None."""
    sign_out()
    try:
        conversation = api().start_conversation(employee_id)
    except ConfigurationError as exc:
        return f"The app isn't set up yet: {exc}"
    except ApiUnavailableError:
        return "The assistant can't be reached right now. Please try again in a moment."
    except ApiError as exc:
        return f"Couldn't sign in ({exc.status})."
    st.session_state[EMPLOYEE_KEY] = employee_id
    st.session_state[CONVERSATION_KEY] = conversation
    return None


def sign_out() -> None:
    """Forget the employee, their conversation and the chat."""
    for key in (EMPLOYEE_KEY, CONVERSATION_KEY, CHAT_KEY):
        st.session_state.pop(key, None)


def require_signed_in() -> tuple[Employee, str]:
    """The signed-in employee and their conversation, or stop the page with a prompt."""
    employee, conversation = signed_in(), conversation_id()
    if employee is None or conversation is None:
        st.info(SIGN_IN_FIRST)
        st.stop()
    return employee, conversation


def require_reviewer() -> Employee:
    """The signed-in reviewer, or stop the page. Navigation hides it too; this is the check."""
    employee = signed_in()
    if employee is None or not is_reviewer(employee):
        st.error("Only an active reviewer can open this page.")
        st.stop()
    return employee
