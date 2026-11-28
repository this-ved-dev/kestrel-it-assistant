"""The MCP server for the four tools: authentication and scope around the plain functions.

Rules every tool follows:

- **Role.** Reading tools need ``Tools.Read``; ``flag_for_human_review`` needs
  ``Decisions.Write``.
- **Scope.** The token must name an employee and a request (the run it was issued for).
  ``employee_id`` and ``request`` must equal them, and ``role`` must be that employee's role.
  The agent's code fills these arguments, and the server checks them again, so changing an
  argument can't reach anyone else's data.
- **Errors** start with a code in brackets (``[forbidden]``, ``[not_found]``,
  ``[invalid_argument]``, ``[conflict]``, ``[internal]``) and never carry a stack trace.

``/healthz`` needs no token and returns no data.

This module deliberately has no ``from __future__ import annotations``: the SDK reads the
tool signatures at runtime to build their schemas.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, cast

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase
from mcp_types import ToolAnnotations
from pydantic import AnyHttpUrl, ConfigDict, Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from kestrel.mcp_server.auth import READ_ROLE, WRITE_ROLE
from kestrel.mcp_server.functions import (
    MAX_ITEM,
    MAX_REASON,
    Eligibility,
    EmployeeInfo,
    EquipmentFunctions,
    PolicyLimits,
    ReviewTicket,
    ToolFailure,
)

PATH = "/mcp"
HEALTH_PATH = "/healthz"
CODE_SUBJECT = "kestrel-gate"
"""The token subject the application uses when code, not the model, flags a request."""

TOOL_ROLES = {
    "get_employee_info": READ_ROLE,
    "get_policy_limits": READ_ROLE,
    "check_request_eligibility": READ_ROLE,
    "flag_for_human_review": WRITE_ROLE,
}
INSTRUCTIONS = (
    "Kestrel's IT equipment records and policy. A token is issued for one decision run and "
    "names its employee and request; no other value is accepted."
)

EmployeeId = Annotated[str, Field(pattern=r"^KES-\d{4}$", description="e.g. KES-1001")]
Role = Annotated[
    str, Field(min_length=1, max_length=40, description="A role bundle ID, e.g. engineering.")
]
ItemId = Annotated[
    str,
    Field(
        min_length=1,
        max_length=MAX_ITEM,
        description="A catalogue item ID, e.g. MON-27, or a short name for anything else.",
    ),
]
RequestId = Annotated[
    str, Field(pattern=r"^REQ-\d{6}$", description="A request number, e.g. REQ-000001.")
]
Reason = Annotated[
    str,
    Field(min_length=1, max_length=MAX_REASON, description="Why a person needs to look at it."),
]

_log = logging.getLogger(__name__)
_Handler = Callable[[Request], Awaitable[Response]]


def _forbidden(message: str) -> ToolError:
    return ToolError(f"[forbidden] {message}")


def _run[T](tool: str, check: Callable[[str, str], None], work: Callable[[str, str], T]) -> T:
    """Check the token's role and claims, run ``work``, and turn failures into coded errors.

    ``check`` and ``work`` get the token's employee and request.
    """
    token = get_access_token()
    if token is None or TOOL_ROLES[tool] not in token.scopes:
        raise _forbidden(f"This tool needs the {TOOL_ROLES[tool]} role.")
    claims = token.claims or {}
    employee, request = claims.get("employee"), claims.get("request")
    if not isinstance(employee, str) or not isinstance(request, str):
        raise _forbidden("This token isn't for a decision run.")
    try:
        check(employee, request)
        return work(employee, request)
    except ToolError:
        raise
    except ToolFailure as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        # The type only: a message could hold a path or someone's data.
        _log.error("tool failed", extra={"tool": tool, "error": type(exc).__name__})
        raise ToolError("[internal] The tool failed.") from None


def _same(name: str, given: str, claimed: str) -> None:
    if given != claimed:
        raise _forbidden(f"This token isn't for that {name}.")


def _tools(functions: EquipmentFunctions) -> list[Callable[..., Any]]:
    def get_employee_info(employee_id: EmployeeId) -> EmployeeInfo:
        """The employee's role, tenure and the equipment on file, with confirmed faults."""
        return _run(
            "get_employee_info",
            lambda employee, _: _same("employee", employee_id, employee),
            lambda *_: functions.get_employee_info(employee_id),
        )

    def get_policy_limits(role: Role) -> PolicyLimits:
        """What the role is eligible for: items, maximum quantities and refresh cycles."""

        def check(employee: str, _: str) -> None:
            _same("role", role, functions.get_employee_info(employee).role or "")

        return _run("get_policy_limits", check, lambda *_: functions.get_policy_limits(role))

    def check_request_eligibility(employee_id: EmployeeId, item: ItemId) -> Eligibility:
        """Whether the request falls within policy, with the rules and clauses behind it.

        For the item being requested, the stored quantity, reason and delivery are
        evaluated (basis "request"). For any other item, one new unit is (basis
        "hypothetical").
        """
        return _run(
            "check_request_eligibility",
            lambda employee, _: _same("employee", employee_id, employee),
            lambda _, number: functions.check_request_eligibility(
                employee_id, item, request_number=number
            ),
        )

    def flag_for_human_review(
        employee_id: EmployeeId, request: RequestId, reason: Reason
    ) -> ReviewTicket:
        """Escalate the request to a human reviewer. Use it when the case is ambiguous.

        Flagging a request again changes nothing and returns the first ticket.
        """

        def check(employee: str, number: str) -> None:
            _same("employee", employee_id, employee)
            _same("request", request, number)

        def work(*_: str) -> ReviewTicket:
            token = get_access_token()
            by = "code" if token is not None and token.subject == CODE_SUBJECT else "agent"
            return functions.flag_for_human_review(employee_id, request, reason, by=by)

        return _run("flag_for_human_review", check, work)

    return [get_employee_info, get_policy_limits, check_request_eligibility, flag_for_human_review]


def build_tools(functions: EquipmentFunctions) -> list[Tool]:
    """The four tools, with strict argument schemas and read-only hints."""
    built = []
    for function in _tools(functions):
        name = function.__name__
        tool = Tool.from_function(
            function,
            name=name,
            annotations=ToolAnnotations(
                read_only_hint=TOOL_ROLES[name] == READ_ROLE,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=False,
            ),
            structured_output=True,
        )
        built.append(_strict(tool))
    return built


def build_equipment_server(
    functions: EquipmentFunctions, verifier: TokenVerifier, *, base_url: str
) -> MCPServer:
    """The server with the four tools and ``/healthz``.

    Args:
        functions: The plain tool functions.
        verifier: Checks each request's bearer token.
        base_url: Where it listens, e.g. ``http://127.0.0.1:8765``.
    """
    server = MCPServer(
        "kestrel-it-equipment",
        instructions=INSTRUCTIONS,
        version="1.0.0",
        token_verifier=verifier,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(base_url),
            resource_server_url=AnyHttpUrl(f"{base_url}{PATH}"),
            validate_token_resource=False,
        ),
        tools=build_tools(functions),
    )

    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    # The SDK's decorator is untyped; naming its type keeps mypy strict here.
    register: Callable[[_Handler], _Handler] = server.custom_route(HEALTH_PATH, methods=["GET"])
    register(health)
    return server


def _strict(tool: Tool) -> Tool:
    """Forbid arguments the tool doesn't declare (the SDK's default ignores them)."""
    base = tool.fn_metadata.arg_model
    config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)
    strict = cast("type[ArgModelBase]", type(base.__name__, (base,), {"model_config": config}))
    tool.fn_metadata.arg_model = strict
    tool.parameters = strict.model_json_schema(by_alias=True)
    return tool
