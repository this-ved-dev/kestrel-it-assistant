"""Who is signed in, and the one service the pages call.

Sign-in is simulated (brief section 7): the sidebar picker offers the demo personas, and
the page code passes the signed-in employee's ID to the service. The model never chooses
an employee. The pages hold no business logic: every decision and check is the service's.

The service is built once per process from the environment (``.env``, then
``KESTREL_*`` variables). A test puts its own in Session State instead.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from kestrel.config import Settings
from kestrel.domain.models import Employee
from kestrel.errors import ConfigurationError
from kestrel.factory import build_app_service
from kestrel.logs import configure_logging
from kestrel.service import Service, ServiceError

ROOT = Path(__file__).resolve().parents[1]
SERVICE_KEY = "kestrel.service"
EMPLOYEE_KEY = "kestrel.employee_id"
MCP_URL = "http://127.0.0.1:8765/mcp"
SIGN_IN_FIRST = "Choose who you are under Sign in as in the sidebar, then sign in."
# Four demo requests (brief section 9), one more employee, and Dana, who reviews.
PERSONAS = ("KES-1001", "KES-1002", "KES-1003", "KES-1013", "KES-1006", "KES-1004")
UNEXPECTED = "Something went wrong. Please try again; if it keeps happening, contact IT."

_log = logging.getLogger("kestrel.app")  # under "kestrel", so the JSON handler gets it


NOT_CONFIGURED = "Kestrel isn't set up correctly. Please contact IT."


@st.cache_resource
def _built() -> Service:
    load_dotenv(os.environ.get("KESTREL_DOTENV") or ROOT / ".env")
    configure_logging(os.environ.get("KESTREL_LOG_LEVEL", "INFO"))
    settings = Settings.from_env(os.environ, ROOT)
    url = os.environ.get("KESTREL_MCP_URL", MCP_URL)
    return build_app_service(settings, environ=os.environ, mcp_url=url)


def service() -> Service:
    """The service the pages call."""
    found = st.session_state.get(SERVICE_KEY)
    return found if isinstance(found, Service) else _built()


def ready() -> bool:
    """Build the service once; on a configuration error, say so safely and log the detail.

    The detail names a file or a variable, never a value, but it is still for the operator
    (``python -m kestrel.check`` prints the same), not for the employee.
    """
    try:
        service()
    except ConfigurationError as exc:
        _log.error("not configured", extra={"error": str(exc)})
        st.error(NOT_CONFIGURED)
        return False
    return True


def personas() -> dict[str, Employee]:
    """The employees the picker offers, in :data:`PERSONAS` order."""
    return {i: service().employee(i) for i in PERSONAS}


def signed_in() -> Employee | None:
    """The employee this session signed in as, if any."""
    employee_id = st.session_state.get(EMPLOYEE_KEY)
    return service().employee(employee_id) if isinstance(employee_id, str) else None


def sign_in(employee_id: str) -> None:
    """Sign in as one of the personas."""
    if employee_id in PERSONAS:
        sign_out()
        st.session_state[EMPLOYEE_KEY] = employee_id


def sign_out() -> None:
    """Forget the employee and everything the pages kept for them."""
    for key in list(st.session_state.keys()):
        if key != SERVICE_KEY:
            del st.session_state[key]


def is_reviewer(employee: Employee) -> bool:
    """Flagged as a reviewer and active today. The service checks again on every action."""
    return employee.is_reviewer and employee.is_active_on(service().clock.today())


def require_signed_in() -> Employee:
    """The signed-in employee, or stop the page with a prompt."""
    employee = signed_in()
    if employee is None:
        st.info(SIGN_IN_FIRST)
        st.stop()
    return employee


def require_reviewer() -> Employee:
    """The signed-in reviewer, or stop the page. Navigation hides the page too."""
    employee = signed_in()
    if employee is None or not is_reviewer(employee):
        st.error("Only an active reviewer can open this page.")
        st.stop()
    return employee


def show_error(exc: Exception) -> None:
    """A safe message: the service's own, or a generic one (details go to the log only)."""
    if isinstance(exc, ServiceError):
        st.error(exc.message)
        return
    _log.error("page failed", extra={"error": type(exc).__name__})
    st.error(UNEXPECTED)
