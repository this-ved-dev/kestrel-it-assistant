"""build_app_service wires the service from settings: offline, over the real MCP server."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from kestrel.config import ConfigurationError, Settings
from kestrel.domain.models import Delivery
from kestrel.domain.requests import RequestStatus
from kestrel.factory import build_app_service, build_equipment_functions
from kestrel.service import Confirmed
from tests.tools.conftest import PRIYA, ROOT
from tests.tools.serving import KEY, serving

OFFLINE = {
    "KESTREL_LLM_PROVIDER": "fake",
    "KESTREL_RETRIEVAL_MODELS": "fake",
    "KESTREL_RECORDS": "sqlite",
    "KESTREL_AS_OF": "2026-11-27",
}
ENVIRON = {"KESTREL_MCP_SIGNING_KEY": base64.urlsafe_b64encode(KEY).decode().rstrip("=")}


def settings(tmp_path: Path, **env: str) -> Settings:
    return Settings.from_env({"KESTREL_DATA_DIR": str(tmp_path), **OFFLINE, **env}, ROOT)


def test_priya_end_to_end_offline_over_mcp(tmp_path: Path) -> None:
    config = settings(tmp_path)
    with serving(build_equipment_functions(config)) as base_url:
        service = build_app_service(config, environ=ENVIRON, mcp_url=f"{base_url}/mcp")

        form = service.read_request(PRIYA, "Could I get a 27-inch monitor at home?")
        view = service.submit(PRIYA, form.draft_id, Confirmed("MON-27", delivery=Delivery.HOME))

    assert view.status is RequestStatus.APPROVED
    assert [s.action.split("(")[0] for s in view.steps if s.kind == "tool"][0] == (
        "check_request_eligibility"
    )
    assert service.my_requests(PRIYA)[0].request_number == view.request_number


def test_the_offline_service_answers_policy_questions(tmp_path: Path) -> None:
    service = build_app_service(
        settings(tmp_path), environ=ENVIRON, mcp_url="http://127.0.0.1:9/mcp"
    )

    answer = service.ask_policy(PRIYA, "How many monitors can an engineer have?")

    assert answer.text


@pytest.mark.parametrize(
    ("env", "url", "message"),
    [
        ({}, "http://example.com/mcp", "127.0.0.1"),
        ({"KESTREL_RECORDS": "memory"}, "http://127.0.0.1:9/mcp", "sqlite"),
    ],
)
def test_bad_wiring_is_refused(tmp_path: Path, env: dict[str, str], url: str, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        build_app_service(settings(tmp_path, **env), environ=ENVIRON, mcp_url=url)


def test_the_signing_key_is_required(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="KESTREL_MCP_SIGNING_KEY"):
        build_app_service(settings(tmp_path), environ={}, mcp_url="http://127.0.0.1:9/mcp")
